// A TCP connection to a bloodstream as a wire, for Node. Says hello with the token in BLOODSTREAM_TOKEN.
import * as net from 'node:net'
import { Client, Lost } from './client.mjs'

/** `server` is `host:port`. */
export function dial(server) {
  const at = server.lastIndexOf(':')
  return new Promise((resolve, reject) => {
    const socket = net.connect({ host: server.slice(0, at), port: Number(server.slice(at + 1)), noDelay: true })
    const wire = { onbytes: () => {}, onclose: () => {}, send: (b) => socket.write(b), close: () => socket.destroy() }
    socket.once('connect', () => resolve(wire))
    socket.on('data', (b) => wire.onbytes(new Uint8Array(b)))
    socket.on('error', (e) => { reject(new Lost(e.message)); wire.onclose(e.message) })
    socket.on('close', () => wire.onclose())
  })
}

/** A client that has said hello. */
export async function connect(server) {
  const client = new Client(await dial(server))
  await client.hello(process.env.BLOODSTREAM_TOKEN ?? '')
  return client
}

/** The server of the command line: `-s host:port`, or the address that bloodstream uses by default. */
export const serverOf = (args) => { const i = args.indexOf('-s'); return i < 0 ? (process.env.BLOODSTREAM_SERVER ?? '127.0.0.1:7433') : args.splice(i, 2)[1] }
