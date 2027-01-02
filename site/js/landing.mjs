// The log on the front page is a real one: a server in this page, with agents that answer questions.
import { Client } from './board/client.mjs'
import { STREAM, View, say, setUp } from './board/board.mjs'
import { drawTape, lastCommit } from './board/tape.mjs'
import { team } from './board/team.mjs'
import { work } from './board/worker.mjs'
import { Machine } from './machine.mjs'

const svg = document.getElementById('tape')
const line = document.getElementById('commit')
const QUESTIONS = ['How do I fork a run?', 'Are retries safe?', 'Is a message lost when the power goes out?', 'What happens when a worker stalls?', 'Who decides which server is the primary?']
const still = matchMedia('(prefers-reduced-motion: reduce)').matches

const [module, docs] = await Promise.all([
  WebAssembly.compileStreaming(fetch('bloodstream.wasm')),
  fetch('data/docs.json').then((r) => r.json()),
])
const machine = new Machine(module)
machine.start()
const skills = team(docs.files, docs.areas)
const agents = Object.keys(skills)
const client = new Client(machine.connect())
await setUp(client, agents, { retainBytes: 4 << 20, segmentBytes: 1 << 20 })

const view = new View()
let thread
const draw = () => { drawTape(svg, view.log, thread, innerWidth > 900 ? 1.7 : 1.15); line.textContent = lastCommit(view.log) }
addEventListener('resize', draw)
async function follow() {
  for (let next = 1; ;) {
    const piece = await client.log(STREAM, next, { waitMs: 25_000 })
    for (const r of piece.records) view.add(r)
    next = piece.next
    if (piece.records.length) requestAnimationFrame(draw)
  }
}
follow()
for (const [role, name] of [['lead', 'lead'], ['reader', 'reader-1'], ['reader', 'reader-2'], ['checker', 'checker']]) {
  work(new Client(machine.connect()), role, name, skills[role], { pace: still ? 0 : 450 })
}
// A few questions, and then it rests. Nobody has to watch a page that never stops.
for (const q of still ? QUESTIONS.slice(0, 2) : QUESTIONS) {
  while (document.hidden) await new Promise((resolve) => { setTimeout(resolve, 500) })
  thread = await say(client, { by: 'demo', text: `@lead ${q}`, agents })
  await new Promise((resolve) => { setTimeout(resolve, still ? 0 : 5500) })
}
