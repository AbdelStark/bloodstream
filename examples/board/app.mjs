// The page of the board. It talks to a bloodstream through one client and draws what the log says.
import { Client, Lost, Refused } from './client.mjs'
import { STREAM, View, branch, newId, say, setUp } from './board.mjs'
import { drawTape, lastCommit } from './tape.mjs'
import { team } from './team.mjs'
import { work } from './worker.mjs'

const LEASE_MS = 6000
const PACE_MS = 1100
const CREW = [['lead', 'lead'], ['reader', 'reader-1'], ['reader', 'reader-2'], ['checker', 'checker'], ['auditor', 'auditor']]
const ABOUT = {
  lead: 'splits a question and gives the answer',
  reader: 'searches the documentation',
  checker: 'looks up every quote, word for word',
  auditor: 'reads the whole log and checks it',
}
const QUESTIONS = [
  '@lead What happens when a worker dies in the middle of a task?',
  '@lead Is a message lost when the power goes out?',
  '@auditor Is the log in order?',
]
const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms) })

function el(tag, { on = {}, ...attributes } = {}, ...children) {
  const e = document.createElement(tag)
  for (const [k, v] of Object.entries(attributes)) {
    if (v === undefined || v === false) continue
    if (k === 'text') e.textContent = v
    else e.setAttribute(k, v === true ? '' : v)
  }
  for (const [k, v] of Object.entries(on)) e.addEventListener(k, v)
  e.append(...children.filter((c) => c != null))
  return e
}

// ---- The disk of the server in this page is kept in IndexedDB, by one tab at a time.

const opened = () => new Promise((resolve, reject) => {
  const r = indexedDB.open('bloodstream-board', 1)
  r.onupgradeneeded = () => r.result.createObjectStore('disk')
  r.onsuccess = () => resolve(r.result)
  r.onerror = () => reject(r.error)
})
async function kept(mode, work) {
  const db = await opened()
  try {
    return await new Promise((resolve, reject) => {
      const t = db.transaction('disk', mode)
      const r = work(t.objectStore('disk'))
      t.oncomplete = () => resolve(r.result)
      t.onerror = t.onabort = () => reject(t.error)
    })
  } finally { db.close() }
}
const isOnlyTab = () => new Promise((resolve) => {
  if (!navigator.locks) return resolve(false)
  navigator.locks.request('bloodstream-board', { ifAvailable: true }, (lock) => {
    resolve(lock !== null)
    return lock ? new Promise(() => {}) : undefined
  }).catch(() => resolve(false))
})

/**
 * Shows the board in `root`.
 *
 * With `machine` (the class of web/machine.mjs and the compiled module) the server and the agents run in
 * this page. With `connect`, which answers a wire, they run somewhere else. `linkTo(path, anchor)` is the
 * address of a place in the documentation.
 */
export async function mount(root, { machine, connect, docs = {}, areas = {}, linkTo = () => undefined }) {
  const inPage = Boolean(machine)
  let client
  let view = new View()
  let agents = []
  let open
  let forkAt
  let server
  let confirmed = 0
  let over = false
  const crew = CREW.map(([role, name]) => ({ role, name, state: 'idle', frozen: false, thaw: undefined, note: '', until: 0 }))

  // ---- The page

  const status = el('p', { class: 'status', role: 'status' })
  const tape = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  tape.setAttribute('role', 'img')
  tape.setAttribute('aria-label', 'The newest records of the log')
  const commit = el('p', { class: 'commit-line' })
  const list = el('ul', { class: 'list' })
  const posts = el('ol', { class: 'posts' })
  const title = el('h2', { class: 'title' })
  const busy = el('p', { class: 'busy' })
  const text = el('textarea', { rows: 3, 'aria-label': 'Your post', maxlength: 4000 })
  const send = el('button', { class: 'main', type: 'submit', text: 'Post' })
  const about = el('p', { class: 'about' })
  const chips = el('div', { class: 'chips' })
  const samples = el('div', { class: 'samples' })
  const trouble = el('p', { class: 'trouble', role: 'alert', hidden: true })
  const roster = el('ul', { class: 'roster' })
  const result = el('p', { class: 'result', role: 'status' })
  const plug = el('button', { type: 'button', text: 'Pull the plug', on: { click: pullPlug } })
  const who = el('input', { type: 'text', value: storage('name') ?? 'you', maxlength: 32, 'aria-label': 'Your name', on: { change: () => storage('name', name()) } })
  const form = el('form', { class: 'composer', on: { submit: (e) => { e.preventDefault(); submit() } } },
    about, samples, text, el('div', { class: 'send' }, chips, inPage ? null : who, send), trouble)
  text.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit() } })

  root.classList.add('board')
  root.replaceChildren(
    el('section', { class: 'tape', 'aria-label': 'The log' }, el('div', { class: 'strip' }, tape), el('div', { class: 'under' }, commit, status)),
    el('div', { class: 'columns' },
      el('section', { class: 'threads', 'aria-label': 'Threads' },
        el('div', { class: 'head' }, el('h2', { text: 'Threads' }), el('button', { type: 'button', text: 'New thread', on: { click: () => { choose(undefined); text.focus() } } })), list),
      el('section', { class: 'thread', 'aria-label': 'Thread' }, title, el('div', { role: 'log', 'aria-label': 'Posts' }, posts), busy, form),
      el('section', { class: 'team', 'aria-label': 'Agents' },
        el('div', { class: 'head' }, el('h2', { text: 'Agents' })), roster,
        inPage ? el('div', { class: 'power' },
          el('h2', { text: 'Power' }),
          el('p', { text: 'Cuts the power of the server during its next commit. It starts again from its disk.' }),
          el('div', { class: 'keys' }, plug, el('button', { type: 'button', class: 'plain', text: 'Start over', on: { click: startOver } })), result) : null)))

  function storage(key, value) {
    try {
      if (value === undefined) return localStorage.getItem(`board.${key}`) || undefined
      localStorage.setItem(`board.${key}`, value)
    } catch { /* not allowed here */ }
  }
  const name = () => (inPage ? 'you' : who.value.trim() || 'you')
  const say_ = (why) => { trouble.hidden = !why; trouble.textContent = why ?? '' }

  // ---- Drawing

  let due = false
  function draw() {
    if (due || over) return
    due = true
    requestAnimationFrame(() => { due = false; drawNow() })
  }

  function drawNow() {
    if (!open && !choosing && view.list.length) open = view.list[0].subject
    drawTape(tape, view.log, open)
    commit.textContent = lastCommit(view.log)
    list.replaceChildren(...view.list.slice(0, 50).map((t) => el('li', {},
      el('button', { type: 'button', class: 'pick', 'aria-current': t.subject === open ? 'true' : undefined, on: { click: () => choose(t.subject) } },
        el('span', { text: t.title.slice(0, 120) || t.subject }),
        el('small', { text: `${t.posts.length} post${t.posts.length === 1 ? '' : 's'}${t.from ? `, forked at ${t.at}` : ''}` })))))
    drawThread()
    drawTeam()
    chips.replaceChildren(...agents.map((a) => el('button', { type: 'button', class: 'chip', text: `@${a}`, on: { click: () => mention(a) } })))
  }

  let shown = { subject: undefined, view: undefined, count: 0 }
  function drawThread() {
    const t = open ? view.threads.get(open) : undefined
    title.textContent = forkAt ? 'Fork' : t ? t.title : 'New thread'
    const all = t?.posts ?? []
    if (shown.subject !== open || shown.view !== view || shown.count > all.length || shown.at !== forkAt?.at) {
      posts.replaceChildren()
      shown = { subject: open, view, count: 0, at: forkAt?.at }
    }
    const visible = forkAt ? all.filter((p) => p.seq <= forkAt.at) : all
    for (const p of visible.slice(shown.count)) posts.append(drawPost(p))
    shown.count = visible.length
    const waiting = t && !forkAt ? view.open(open) : []
    busy.textContent = waiting.length ? `${waiting.length} task${waiting.length > 1 ? 's' : ''} open: ${[...new Set(waiting.map((w) => w.agent))].join(', ')}` : ''
    about.replaceChildren(...(forkAt
      ? [`Your post continues from number ${forkAt.at} in a new thread. Nothing is copied. `, el('button', { type: 'button', class: 'plain', text: 'Cancel', on: { click: () => { forkAt = undefined; draw() } } })]
      : t ? [] : ['Mention an agent to give it a task.']))
    samples.replaceChildren(...(t ? [] : QUESTIONS.filter(() => inPage || agents.includes('lead')).map((q) => el('button', { type: 'button', class: 'sample', text: q, on: { click: () => { text.value = q; text.focus() } } }))))
    text.placeholder = t && !forkAt ? 'Reply' : 'Write a post'
  }

  function drawPost(p) {
    const body = el('p', { class: 'text' })
    for (const piece of p.text.split(/((?<![\w@])@[a-z0-9_-]+)/g)) body.append(/^@/.test(piece) ? el('b', { text: piece }) : piece)
    const cites = p.cites.slice(0, 6).map((c) => {
      const href = linkTo(String(c.path), String(c.anchor ?? ''))
      const source = `${c.path}${c.heading ? `, ${c.heading}` : ''}`
      // The answer is its first quote already.
      return el('blockquote', {}, c.quote === p.text ? null : el('p', { text: String(c.quote) }), href ? el('a', { href, text: source }) : el('cite', { text: source }))
    })
    return el('li', { class: `post ${/^\w+$/.test(p.kind) ? p.kind : 'post'}${p.shared ? ' shared' : ''}` },
      el('div', { class: 'by' }, el('strong', { text: p.by }), el('span', { class: 'seq', text: `${p.seq}`, title: 'Number in the log' }),
        el('time', { text: new Date(p.time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) }),
        el('button', { type: 'button', class: 'plain fork', text: 'Fork from here', 'aria-label': `Fork from here, post ${p.seq}`, on: { click: () => { forkAt = { thread: open, at: p.seq }; draw(); text.focus() } } })),
      body, ...cites)
  }

  const cards = new Map()
  function drawTeam() {
    if (!inPage) {
      const queues = server?.streams[0]?.consumers ?? []
      roster.replaceChildren(...queues.map((q) => {
        const waiting = [...view.tasks.values()].filter((t) => t.agent === q.name && t.state !== 'done').length
        return el('li', {}, el('div', { class: 'who' }, el('strong', { text: `@${q.name}` })), el('p', { text: ABOUT[q.name] ?? `takes ${q.filter}` }),
          el('p', { class: 'state', text: waiting ? `${waiting} open, ${q.pending} handed out` : 'nothing to do' }))
      }))
      if (!queues.length) roster.replaceChildren(el('li', { text: 'No agent has a queue yet. Start some with agents.mjs.' }))
      return
    }
    for (const a of crew) {
      let card = cards.get(a)
      if (!card) {
        const button = el('button', { type: 'button', on: { click: () => freeze(a) } })
        const state = el('p', { class: 'state' })
        const bar = el('progress', { max: 1, value: 0, 'aria-hidden': 'true' })
        const li = el('li', {}, el('div', { class: 'who' }, el('strong', { text: a.name }), button), el('p', { text: ABOUT[a.role] }), state, bar)
        card = { li, button, state, bar }
        cards.set(a, card)
        roster.append(li)
      }
      const left = Math.max(0, a.until - Date.now())
      card.li.className = `${a.state}${a.frozen ? ' frozen' : ''}`
      card.button.textContent = a.frozen ? 'Thaw' : 'Freeze'
      card.button.setAttribute('aria-label', `${a.frozen ? 'Thaw' : 'Freeze'} ${a.name}`)
      card.state.textContent = a.state !== 'working' ? (a.note || (a.frozen ? 'frozen, with nothing in hand' : 'waiting for work'))
        : left > 0 ? `task ${a.task}${a.frozen ? ', frozen' : ''}, lease ends in ${(left / 1000).toFixed(0)} s`
          : `task ${a.task}: the lease is over. Anyone may take it.`
      card.bar.value = a.state === 'working' ? left / LEASE_MS : 0
    }
  }

  // ---- What people do

  let choosing = false
  function choose(subject) {
    open = subject
    choosing = subject === undefined
    forkAt = undefined
    say_()
    draw()
  }

  function mention(agent) {
    text.value = `${text.value}${text.value && !/\s$/.test(text.value) ? ' ' : ''}@${agent} `
    text.focus()
  }

  async function submit() {
    const words = text.value.trim()
    if (!words || send.disabled) return
    send.disabled = true
    say_()
    const fork = forkAt
    // The same ids in every attempt: if the first one was stored after all, the next one changes nothing.
    const [id, target] = [newId(), fork || !open ? `thread.${newId()}` : open]
    for (let attempt = 0; ; attempt++) {
      try {
        if (fork) await branch(client, { thread: fork.thread, at: fork.at, by: name(), text: words, agents, id, to: target })
        else await say(client, { thread: target, by: name(), text: words, agents, id })
        text.value = ''
        choose(target)
        break
      } catch (e) {
        if (!(e instanceof Lost) || attempt === 20) { say_(e instanceof Refused ? `The server refused this: ${e.message}` : e.message); break }
        say_('The connection is gone. Your post will be sent again, with the same id.')
        await sleep(400)
      }
    }
    if (trouble.textContent.startsWith('The connection')) say_()
    send.disabled = false
  }

  function freeze(a) {
    a.frozen = !a.frozen
    a.note = ''
    if (!a.frozen) { a.thaw?.(); a.thaw = undefined }
    draw()
  }

  function pullPlug() {
    plug.disabled = true
    result.textContent = 'The power fails during the next commit.'
    engine.pullPlug()
  }

  async function startOver() {
    over = true
    saving = false
    await kept('readwrite', (s) => s.delete('image')).catch(() => {})
    location.reload()
  }

  // ---- The server in this page

  let engine
  let saving = false
  let saveTimer
  const save = () => {
    clearTimeout(saveTimer)
    saveTimer = undefined
    if (saving && engine.on) kept('readwrite', (s) => s.put(engine.image(), 'image')).catch(() => { saving = false })
  }

  async function boot() {
    saving = await isOnlyTab()
    const image = saving ? await kept('readonly', (s) => s.get('image')).catch(() => undefined) : undefined
    const start = (bytes) => { const m = new machine.Machine(machine.module, bytes); return m.start() ? m : undefined }
    try { engine = image && start(image) } catch { /* an old or damaged image */ }
    engine ??= start()
    engine.onround = () => { if (saving) saveTimer ??= setTimeout(save, 400) }
    addEventListener('pagehide', save)
    engine.onpower = async (on) => {
      if (on || over) return
      document.body.classList.add('dark')
      status.textContent = 'No power.'
      const before = confirmed
      await sleep(1400)
      const began = performance.now()
      const good = engine.start()
      const ms = performance.now() - began
      document.body.classList.remove('dark')
      if (!good) { result.textContent = 'The server did not start again.'; return }
      await join()
      const found = server.streams[0]?.last_seq ?? 0
      result.textContent = found >= before
        ? `The server was back in ${ms.toFixed(1)} ms. Confirmed before the cut: ${before} messages. On the disk: ${found}. Nothing confirmed was lost.`
        : `Confirmed before the cut: ${before} messages. On the disk: ${found}. This is a bug. Please report it.`
      plug.disabled = false
    }
    const skills = team(docs, areas)
    for (const a of crew) hire(a, skills[a.role])
  }

  /** An agent has a connection of its own, and comes back when the server does. */
  async function hire(a, skill) {
    while (!over) {
      if (engine.on && agents.length) {
        await work(new Client(engine.connect()), a.role, a.name, skill, {
          pace: PACE_MS,
          hold: async () => { while (a.frozen) await new Promise((resolve) => { a.thaw = resolve }) },
          show: ({ state, task }) => {
            a.state = state === 'working' ? 'working' : 'idle'
            if (state === 'working') { a.task = task.seq; a.until = task.deadlineMs; a.note = '' }
            if (state === 'refused') a.note = `the commit for task ${task.seq} was refused. Another agent did it.`
            if (state === 'done') a.note = ''
            draw()
          },
        })
      }
      await sleep(200)
    }
  }

  // ---- Following the log

  const askable = () => server.streams[0].consumers.filter((q) => q.filter === `ask.${q.name}`).map((q) => q.name)

  /** Connects, and reads the log from its beginning. */
  async function join() {
    client = new Client(inPage ? engine.connect() : await connect())
    if (inPage) await setUp(client, Object.keys(ABOUT), { leaseMs: LEASE_MS, retainBytes: 8 << 20, segmentBytes: 1 << 20 })
    server = await client.info(STREAM)
    const mine = server.streams[0]
    agents = askable()
    view = new View()
    status.textContent = inPage
      ? `bloodstream ${server.version} in this page. ${saving ? 'Saved in this browser.' : 'Not saved: another tab has the board.'}`
      : `bloodstream ${server.version}, connected.`
    follow(client, mine.first_seq)
  }

  async function follow(c, next) {
    try {
      for (;;) {
        const piece = await c.log(STREAM, next, { waitMs: 25_000 })
        for (const r of piece.records) view.add(r)
        next = piece.next
        confirmed = Math.max(confirmed, next - 1)
        if (piece.records.length) draw()
      }
    } catch (e) {
      if (!(e instanceof Lost)) { say_(e.message); return }
      if (inPage || over) return
      status.textContent = 'Connection lost. Trying again.'
      for (;;) {
        await sleep(1000)
        try { await join(); return } catch { /* not yet */ }
      }
    }
  }

  /** Asks for the state of the queues, which the log does not always show at once. */
  async function look() {
    try {
      const now = view
      server = await client.info(STREAM)
      agents = askable()
      now.settle(server.streams[0].consumers)
      draw()
    } catch { /* `follow` or the power switch connects again */ }
  }

  // ---- Start

  if (inPage) await boot()
  await join()
  draw()
  addEventListener('resize', draw)
  setInterval(async () => {
    if (document.hidden) return
    if (crew.some((a) => a.state === 'working')) drawTeam()
    if (!inPage || [...view.tasks.values()].some((t) => t.state !== 'done')) await look()
  }, inPage ? 250 : 2000)
  if (inPage && server.streams[0].last_seq === 0) await say(client, { by: 'demo', text: QUESTIONS[0], agents })
}
