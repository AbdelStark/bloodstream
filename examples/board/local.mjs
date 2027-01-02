// The board against a real server, through the WebSocket of serve.mjs.
import { mount } from './app.mjs'

const connect = () => new Promise((resolve, reject) => {
  const socket = new WebSocket(`ws://${location.host}/stream`)
  socket.binaryType = 'arraybuffer'
  const wire = { onbytes: () => {}, onclose: () => {}, send: (b) => socket.send(b), close: () => socket.close() }
  socket.onopen = () => resolve(wire)
  socket.onmessage = (e) => wire.onbytes(new Uint8Array(e.data))
  socket.onclose = (e) => { wire.onclose(e.reason || undefined); reject(new Error('no connection')) }
})
const linkTo = (path, anchor) => (/^[\w./-]+\.md$/.test(path) ? `https://github.com/AbdelStark/bloodstream/blob/main/${path}${anchor ? `#${encodeURIComponent(anchor)}` : ''}` : undefined)

mount(document.getElementById('board'), { connect, linkTo })
