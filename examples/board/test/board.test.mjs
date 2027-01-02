// The board on the engine of the server, in Node. Needs bloodstream.wasm in the root of the repository:
//   blood build bloodstream.web --target wasm32-unknown-unknown --emit cdylib --release -o bloodstream.wasm
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { Machine } from '../../../web/machine.mjs'
import { STREAM, View, branch, mentions, newId, readPost, say, setUp } from '../board.mjs'
import { Client, Lost, Refused } from '../client.mjs'
import { AREAS, FILES } from '../docs.mjs'
import { passages, search, team } from '../team.mjs'
import { work } from '../worker.mjs'

const root = new URL('../../../', import.meta.url)
const module = new WebAssembly.Module(readFileSync(new URL('bloodstream.wasm', root)))
const docs = Object.fromEntries(FILES.map((path) => [path, readFileSync(new URL(path, root), 'utf8')]))
const skills = team(docs, AREAS)
const names = Object.keys(skills)
const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms) })

async function until(check, ms = 5000) {
  const end = Date.now() + ms
  for (;;) {
    const got = await check()
    if (got) return got
    if (Date.now() > end) assert.fail(`not in ${ms} ms: ${check}`)
    await sleep(10)
  }
}

async function board(leaseMs = 5000, image) {
  const machine = new Machine(module, image)
  assert.ok(machine.start())
  const client = new Client(machine.connect())
  await setUp(client, names, { leaseMs })
  return { machine, client }
}
const read = async (client, thread) => (await client.history(STREAM, thread)).map(readPost)

test('the module needs entropy and a place for its log, and nothing else', () => {
  assert.deepEqual(WebAssembly.Module.imports(module).map((i) => i.name).sort(), ['bw_host_entropy', 'bw_host_log'])
})

test('a question is split, searched, checked and answered once', async () => {
  const { machine, client } = await board()
  for (const role of ['lead', 'reader', 'reader', 'checker', 'checker', 'auditor']) work(new Client(machine.connect()), role, role, skills[role])
  const thread = await say(client, { by: 'ann', text: '@lead @auditor Are retries safe?', agents: names })
  const idle = async () => (await client.info(STREAM)).streams[0].consumers.every((q) => q.pending === 0)
  await until(async () => (await read(client, thread)).some((p) => p.kind === 'answer') && await idle())
  const posts = await read(client, thread)
  const count = (kind) => posts.filter((p) => p.kind === kind).length
  assert.deepEqual(['plan', 'quote', 'check', 'answer', 'audit'].map(count), [1, 3, 1, 1, 1])
  const answer = posts.find((p) => p.kind === 'answer')
  assert.match(answer.text, /message id/)
  assert.ok(docs[answer.cites[0].path])
  client.close()
})

test('the one who lost the lease stores nothing', async () => {
  const { machine, client } = await board(150)
  const thread = await say(client, { by: 'ann', text: '@reader How do I fork a run?', agents: names })
  const seen = []
  let thaw
  const frozen = new Promise((resolve) => { thaw = resolve })
  work(new Client(machine.connect()), 'reader', 'slow', skills.reader, { hold: () => frozen, show: (s) => seen.push(s.state) })
  await until(() => seen.includes('working'))
  work(new Client(machine.connect()), 'reader', 'quick', skills.reader)
  await until(async () => (await read(client, thread)).length === 2)
  thaw()
  await until(() => seen.includes('refused'))
  assert.deepEqual((await read(client, thread)).map((p) => p.by), ['ann', 'quick'])
  client.close()
})

test('a fork shares the posts up to its point', async () => {
  const { client } = await board()
  const thread = await say(client, { by: 'ann', text: 'one', agents: [] })
  await say(client, { thread, by: 'ben', text: 'two', agents: [] })
  const view = new View()
  const first = await client.log(STREAM)
  const at = first.records.find((r) => r.kind === 1).seq
  const live = client.log(STREAM, first.next, { waitMs: 2000 })
  const fork = await branch(client, { thread, at, by: 'cat', text: 'another way', agents: [] })
  for (const r of [...first.records, ...(await live).records]) view.add(r)
  const texts = ['one', 'another way']
  assert.deepEqual((await read(client, fork)).map((p) => p.text), texts)
  assert.deepEqual(view.threads.get(fork).posts.map((p) => p.text), texts)
  assert.equal(view.threads.get(fork).title, 'another way')
  assert.equal(view.threads.get(thread).posts.length, 2)
  client.close()
})

test('a power cut keeps what was confirmed, and a repeated post appears once', async () => {
  const { machine } = await board()
  const thread = `thread.${newId()}`
  const confirmed = []
  for (let round = 0; round < 25; round++) {
    let client = new Client(machine.connect())
    const off = new Promise((resolve) => { machine.onpower = (on) => { if (!on) resolve() } })
    const id = newId()
    const text = `post ${round}`
    machine.pullPlug()
    const sent = say(client, { thread, by: 'ann', text, agents: names, id }).then(() => true, (e) => { assert.ok(e instanceof Lost); return false })
    await off
    assert.equal(await sent, false)
    assert.ok(machine.start())
    client = new Client(machine.connect())
    const before = await read(client, thread).catch((e) => { assert.ok(e instanceof Refused); return [] })
    assert.deepEqual(before.map((p) => p.text).filter((t) => t !== text), confirmed)
    await say(client, { thread, by: 'ann', text, agents: names, id })
    confirmed.push(text)
    assert.deepEqual((await read(client, thread)).map((p) => p.text), confirmed)
    client.close()
  }
  // The flushed files are the whole board.
  const again = await board(5000, machine.image())
  assert.deepEqual((await read(again.client, thread)).map((p) => p.text), confirmed)
  again.client.close()
  assert.throws(() => new Machine(module, new Uint8Array([9, 9, 9])), /image/)
})

test('mentions and plain text', () => {
  assert.deepEqual(mentions('@lead, ask @reader and @reader. not a@lead or @nobody', names), ['lead', 'reader'])
  const p = readPost({ seq: 1, time: 0, id: 'done-claude-7', payload: new TextEncoder().encode('hello') })
  assert.deepEqual([p.by, p.text, p.kind], ['claude', 'hello', 'post'])
  for (const raw of ['null', '[]', '{"text":1}', '{"text":"x","by":{},"kind":[],"cites":7}']) assert.equal(typeof readPost({ seq: 1, time: 0, id: '', payload: new TextEncoder().encode(raw) }).text, 'string')
})

test('search finds the passage, and nothing for what the files do not know', () => {
  const list = passages(docs)
  const best = (q) => search(list, q)[0]
  assert.match(best('What happens when a worker dies in the middle of a task?').text, /lease/i)
  assert.match(best('can I use TLS?').text, /TLS/)
  assert.equal(best('What is the weather in Paris?'), undefined)
})
