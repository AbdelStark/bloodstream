#!/usr/bin/env node
// Serves the board on http://localhost:7480 and carries its requests to a bloodstream server.
//
//   node examples/board/serve.mjs [-s host:port]
//
// This is for your own machine. It listens on the loopback address, answers only pages that it served
// itself, and lets them read, publish and fork on the stream of the board and nothing else. The token for
// the server stays here.
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { fileURLToPath } from 'node:url'
import { posix } from 'node:path'
import { STREAM, setUp } from './board.mjs'
import { connect, dial, serverOf } from './tcp.mjs'

const root = fileURLToPath(new URL('../../', import.meta.url))
const PORT = Number(process.env.PORT ?? 7480)
const TYPES = { html: 'text/html; charset=utf-8', css: 'text/css', mjs: 'text/javascript', svg: 'image/svg+xml', woff2: 'font/woff2' }
const OPEN = /^(?:examples\/board\/[\w.-]+\.(?:mjs|css|html)|branding\/(?:tokens\.css|(?:fonts|icons)\/[\w-]+\.(?:woff2|svg))|site\/assets\/base\.css)$/

const MAX_REQUEST = 1 << 20
const INFO = 4, PUBLISH = 5, FETCH = 6, HISTORY = 7, FORK = 8
const ALLOWED = new Set([INFO, PUBLISH, FETCH, HISTORY, FORK])

/** Whether a page may send this frame: one of a few requests, on the stream of the board. */
export function isAllowed(frame) {
  if (frame.length < 10 || !ALLOWED.has(frame[8])) return false
  const n = frame[9]
  return frame.subarray(10, 10 + n).toString('latin1') === STREAM
}

/** The WebSocket message in front of `b`, as `{ size, op, last, data }`. `undefined` if it is not whole, `null` if it is not allowed. */
export function message(b) {
  if (b.length < 2) return undefined
  let n = b[1] & 127
  let at = 2
  // Pages mask what they send.
  if (!(b[1] & 128) || b[0] & 0x70) return null
  if (n === 126) { if (b.length < 4) return undefined; n = b.readUInt16BE(2); at = 4 }
  else if (n === 127) { if (b.length < 10) return undefined; n = Number(b.readBigUInt64BE(2)); at = 10 }
  if (n > MAX_REQUEST) return null
  if (b.length < at + 4 + n) return undefined
  const mask = b.subarray(at, at + 4)
  const data = Buffer.from(b.subarray(at + 4, at + 4 + n))
  for (let i = 0; i < n; i++) data[i] ^= mask[i & 3]
  return { size: at + 4 + n, op: b[0] & 15, last: (b[0] & 128) !== 0, data }
}

function wrap(op, data) {
  const n = data.length
  const head = Buffer.alloc(n < 126 ? 2 : n < 65_536 ? 4 : 10)
  head[0] = 128 | op
  if (n < 126) head[1] = n
  else if (n < 65_536) { head[1] = 126; head.writeUInt16BE(n, 2) }
  else { head[1] = 127; head.writeBigUInt64BE(BigInt(n), 2) }
  return Buffer.concat([head, data])
}

async function carry(server, socket) {
  const hello = Buffer.alloc(12)
  const token = Buffer.from(process.env.BLOODSTREAM_TOKEN ?? '')
  hello.writeUInt32LE(8 + token.length, 0)
  hello[8] = 1
  hello.writeUInt16LE(1, 9)
  hello[11] = token.length

  let wire
  try { wire = await dial(server) } catch { socket.end(wrap(8, closing(1013, 'the server does not answer'))); return }
  let greeting = Buffer.alloc(0)
  let greeted = false
  let inbox = Buffer.alloc(0)
  const stop = (why) => { wire.close(); if (!socket.destroyed) socket.end(wrap(8, closing(1000, why))) }
  wire.onclose = (why) => stop(why ?? 'the server closed the connection')
  wire.onbytes = (bytes) => {
    let b = Buffer.from(bytes)
    if (!greeted) {
      greeting = Buffer.concat([greeting, b])
      if (greeting.length < 4 || greeting.length < greeting.readUInt32LE(0) + 4) return
      if (greeting[8] === 255) return stop('the server refused the token')
      b = greeting.subarray(greeting.readUInt32LE(0) + 4)
      greeted = true
    }
    if (b.length) socket.write(wrap(2, b))
  }
  wire.send(Buffer.concat([hello, token]))
  const read = (b) => {
    inbox = Buffer.concat([inbox, b])
    for (;;) {
      const m = message(inbox)
      if (m === undefined) return
      if (m === null) return stop('not a message of the board')
      inbox = inbox.subarray(m.size)
      if (m.op === 8) return stop('')
      if (m.op === 9) { socket.write(wrap(10, m.data)); continue }
      if (m.op === 10) continue
      // The page sends one request in each message.
      if (m.op !== 2 || !m.last || m.data.length < 9 || m.data.readUInt32LE(0) + 4 !== m.data.length || !isAllowed(m.data)) return stop('this request is not allowed here')
      wire.send(m.data)
    }
  }
  socket.on('data', read)
  socket.on('close', () => wire.close())
}

const closing = (code, why) => { const b = Buffer.alloc(2 + Buffer.byteLength(why)); b.writeUInt16BE(code); b.write(why, 2); return b.subarray(0, 125) }

/** Starts the page on `port` for the server at `server`. */
export function start(server, port) {
  // A page of another site can reach this port too, and a name that points here too. Both say so in these headers.
  const isOurs = (request) => [`localhost:${http.address().port}`, `127.0.0.1:${http.address().port}`].includes(request.headers.host)
  const http = createServer(async (request, response) => {
    const path = posix.normalize(new URL(request.url, 'http://x').pathname).slice(1) || 'examples/board/index.html'
    if (!isOurs(request) || request.method !== 'GET' || !OPEN.test(path)) { response.writeHead(404).end('Not found\n'); return }
    try {
      const body = await readFile(root + path)
      response.writeHead(200, { 'content-type': TYPES[path.split('.').pop()], 'cache-control': 'no-cache', 'x-content-type-options': 'nosniff', 'content-security-policy': "default-src 'self'; frame-ancestors 'none'" }).end(body)
    } catch { response.writeHead(404).end('Not found\n') }
  })
  http.on('upgrade', (request, socket) => {
    socket.on('error', () => socket.destroy())
    const key = request.headers['sec-websocket-key']
    if (!isOurs(request) || request.headers.origin !== `http://${request.headers.host}` || request.url !== '/stream' || !key) {
      socket.end('HTTP/1.1 403 Forbidden\r\nconnection: close\r\n\r\n')
      return
    }
    const accept = createHash('sha1').update(`${key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11`).digest('base64')
    socket.write(`HTTP/1.1 101 Switching Protocols\r\nupgrade: websocket\r\nconnection: Upgrade\r\nsec-websocket-accept: ${accept}\r\n\r\n`)
    carry(server, socket)
  })
  return new Promise((resolve, reject) => { http.on('error', reject); http.listen(port, '127.0.0.1', () => resolve(http)) })
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const server = serverOf(process.argv)
  try {
    const client = await connect(server)
    await setUp(client, [])
    client.close()
    await start(server, PORT)
  } catch (e) {
    console.error(`${server}: ${e.message}`)
    process.exit(1)
  }
  console.log(`The board is on http://localhost:${PORT}, its stream on ${server}. Agents: node examples/board/agents.mjs`)
}
