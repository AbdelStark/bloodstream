// The board on a real server process. Needs the program ./bloodstream in the root of the repository.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import * as net from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import test, { after, before } from 'node:test'
import { fileURLToPath } from 'node:url'
import { STREAM, readPost, say, setUp } from '../board.mjs'
import { Client } from '../client.mjs'
import { isAllowed, message, start } from '../serve.mjs'
import { connect } from '../tcp.mjs'

const root = fileURLToPath(new URL('../../../', import.meta.url))
const program = join(root, 'bloodstream')
const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms) })
const children = []
const run = (command, args, options = {}) => { const c = spawn(command, args, { cwd: root, stdio: ['pipe', 'pipe', 'inherit'], ...options }); children.push(c); return c }

async function until(check, ms = 15_000) {
  for (const end = Date.now() + ms; ;) {
    const got = await Promise.resolve().then(check).catch(() => undefined)
    if (got) return got
    if (Date.now() > end) assert.fail(`not in ${ms} ms: ${check}`)
    await sleep(30)
  }
}
const freePort = () => new Promise((resolve) => { const s = net.createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => resolve(port)) }) })

let dir, server, client, http, origin
before(async () => {
  dir = mkdtempSync(join(tmpdir(), 'board-'))
  server = `127.0.0.1:${await freePort()}`
  process.env.BLOODSTREAM_TOKEN = 'secret'
  run(program, ['serve', '--dir', dir, '--listen', server])
  client = await until(() => connect(server))
  await setUp(client, ['lead', 'reader', 'checker', 'auditor', 'claude'], { leaseMs: 1500 })
  http = await start(server, 0)
  origin = `http://localhost:${http.address().port}`
})
after(() => { for (const c of children) c.kill('SIGKILL'); rmSync(dir, { recursive: true, force: true }) })

const open = (headers = { origin }) => new Promise((resolve, reject) => {
  const socket = new WebSocket(`${origin.replace('http', 'ws')}/stream`, { headers })
  socket.binaryType = 'arraybuffer'
  const wire = { onbytes: () => {}, onclose: () => {}, send: (b) => socket.send(b), close: () => socket.close() }
  socket.onopen = () => resolve(wire)
  socket.onmessage = (e) => wire.onbytes(new Uint8Array(e.data))
  socket.onclose = (e) => wire.onclose(e.reason)
  socket.onerror = () => reject(new Error('refused'))
})
const read = async (thread) => (await client.history(STREAM, thread)).map(readPost)

test('a page can post and read through the bridge', async () => {
  const page = new Client(await open())
  const thread = await say(page, { by: 'ann', text: 'x'.repeat(70_000), agents: [] })
  assert.equal((await page.history(STREAM, thread)).length, 1)
  assert.equal((await page.info(STREAM)).streams[0].name, STREAM)
  page.close()
})

test('the bridge refuses other pages, other requests and other files', async () => {
  await assert.rejects(open({ origin: 'https://example.com' }))
  await assert.rejects(open({}))
  for (const attempt of [(p) => p.createStream('mine'), (p) => p.publish('other', [{ subject: 'a' }]), (p) => p.info(''), (p) => p.pull(STREAM, 'reader')]) {
    await assert.rejects(attempt(new Client(await open())), /not allowed/)
  }
  const status = async (path, headers) => (await fetch(origin + path, { headers })).status
  assert.equal(await status('/'), 200)
  assert.equal(await status('/examples/board/app.mjs'), 200)
  for (const path of ['/package.lock', '/.git/config', '/examples/board/../../package.lock', '/examples/board/%2e%2e/%2e%2e/.git/config', '/examples/board/test/server.test.mjs']) assert.equal(await status(path), 404, path)
  // A name of somebody else that points to this machine.
  const other = await new Promise((resolve) => {
    const s = net.connect(http.address().port, '127.0.0.1', () => s.write('GET / HTTP/1.1\r\nhost: evil.example\r\nconnection: close\r\n\r\n'))
    s.once('data', (b) => resolve(b.toString()))
  })
  assert.match(other, /^HTTP\/1.1 404/)
})

test('frames that are cut, too long or not masked', () => {
  assert.equal(message(Buffer.from([0x82])), undefined)
  assert.equal(message(Buffer.from([0x82, 0x85, 1, 2])), undefined)
  assert.equal(message(Buffer.from([0x82, 0x01, 1])), null)
  assert.equal(message(Buffer.from([0x82, 0xff, 255, 255, 255, 255, 255, 255, 255, 255])), null)
  assert.equal(isAllowed(Buffer.alloc(9)), false)
})

test('an agent that is killed in the middle of a task is replaced, and the question is answered once', async () => {
  const args = (...names) => ['examples/board/agents.mjs', '-s', server, ...names]
  const victim = run(process.execPath, args('reader'), { env: { ...process.env, PACE_MS: '60000' } })
  const thread = await say(client, { by: 'ann', text: '@lead Is a message lost when the power goes out?', agents: ['lead'] })
  run(process.execPath, args('lead', 'checker'), { env: { ...process.env, PACE_MS: '0' } })
  for await (const line of createInterface({ input: victim.stdout })) if (/working/.test(line)) break
  victim.kill('SIGKILL')
  run(process.execPath, args('reader'), { env: { ...process.env, PACE_MS: '0' } })
  await until(async () => (await read(thread)).some((p) => p.kind === 'answer'))
  const kinds = (await read(thread)).map((p) => p.kind).sort()
  assert.deepEqual(kinds, ['answer', 'check', 'plan', 'post', 'quote', 'quote', 'quote'])
})

test('an agent joins with the tools of bloodstream mcp', async () => {
  const thread = await say(client, { by: 'ann', text: '@claude what do you think?', agents: ['claude'] })
  const mcp = run(program, ['mcp', '-s', server])
  const answers = createInterface({ input: mcp.stdout })[Symbol.asyncIterator]()
  let id = 0
  const ask = async (method, params) => {
    mcp.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id: ++id, method, params })}\n`)
    return JSON.parse((await answers.next()).value).result
  }
  const use = async (name, args) => { const r = await ask('tools/call', { name, arguments: { stream: STREAM, ...args } }); assert.ok(!r.isError, r.content?.[0]?.text); return r.content[0].text }
  await ask('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'test', version: '1' } })
  mcp.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' })}\n`)
  const task = JSON.parse((await use('claim', { queue: 'claude' })).split('\n')[1])
  const { thread: subject } = JSON.parse(task.data)
  assert.equal(subject, thread)
  assert.match(await use('history', { subject }), /what do you think/)
  await use('complete', { queue: 'claude', lease: task.lease, subject, text: 'Looks good.' })
  const last = (await read(thread)).at(-1)
  assert.deepEqual([last.by, last.text], ['claude', 'Looks good.'])
})
