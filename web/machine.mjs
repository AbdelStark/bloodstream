// The host of bloodstream.wasm: a whole server in this page or in Node, without a socket.
//
// It gives the module what the loop of the real server gives the engine: bytes of clients, the time,
// and rounds. A round commits everything that arrived and only then hands out the answers.

const MAX = 0xffffffffffffffffn
const PIECE = 65_536

const soon = globalThis.setImmediate ?? ((work) => {
  const c = new MessageChannel()
  c.port1.onmessage = () => { c.port1.close(); work() }
  c.port2.postMessage(0)
})

export class Machine {
  #e
  #h
  #wires = new Map()
  #due = false
  #timer
  #armed = false
  /** Called with `false` when the power fails and with `true` when the server is back. */
  onpower = () => {}
  /** Called after each round. */
  onround = () => {}
  /** Lines that the server wrote to its log. */
  onlog = () => {}
  on = false

  /** `image` is what `image()` of an earlier machine answered: the files on its disk. */
  constructor(module, image = new Uint8Array(0)) {
    const bytes = (at, n) => new Uint8Array(this.#e.memory.buffer, at >>> 0, n >>> 0)
    const instance = new WebAssembly.Instance(module, {
      env: {
        bw_host_entropy: (at, n) => { crypto.getRandomValues(bytes(at, n)); return 0 },
        bw_host_log: (at, n) => this.onlog(new TextDecoder().decode(bytes(at, n).slice())),
      },
    })
    this.#e = instance.exports
    this.#e.__wasm_call_ctors?.()
    this.#h = this.#with(image, (at) => this.#e.bw_boot(at, image.length))
    if (this.#h === 0n) throw new Error('this is not the image of a disk')
  }

  /** Runs the recovery on what the disk holds. `false` if the server does not start; `onlog` says why. */
  start() {
    this.on = this.#e.bw_start(this.#h, this.#wall()) === 0
    if (this.on) this.onpower(true)
    return this.on
  }

  /** A connection, as a wire for `Client`. */
  connect() {
    const slot = this.on ? this.#e.bw_connect(this.#h) : -1
    const wire = {
      onbytes: () => {},
      onclose: () => {},
      send: (b) => {
        if (this.#wires.get(slot) !== wire) return
        const good = this.#with(b, (at) => this.#e.bw_send(this.#h, slot, at, b.length, this.#wall(), this.#mono()))
        if (good !== 0) return this.#drop(slot, 'the server hung up')
        this.#soon()
      },
      close: () => {
        if (this.#wires.get(slot) !== wire) return
        this.#wires.delete(slot)
        this.#e.bw_hang_up(this.#h, slot)
      },
    }
    if (slot >= 0) this.#wires.set(slot, wire)
    else soon(() => wire.onclose('there is no power'))
    return wire
  }

  /** Lets the power fail while the disk works on the next commit, or now a moment later if nobody writes. */
  pullPlug() {
    if (!this.on) return
    this.#armed = true
    // A commit is a write and then a flush. Fail before one of them or after it.
    const pick = crypto.getRandomValues(new Uint8Array(2))
    this.#e.bw_arm(this.#h, 1 + (pick[0] % 2), pick[1] % 2)
    setTimeout(() => { if (this.#armed) this.#fail() }, 1500)
  }

  /** The files that would survive a power cut now. */
  image() {
    const n = Number(this.#e.bw_image(this.#h))
    const out = new Uint8Array(n)
    const at = this.#alloc(PIECE)
    for (let k = 0; k < n; k += PIECE) {
      const got = this.#e.bw_image_read(this.#h, BigInt(k), at, PIECE)
      out.set(new Uint8Array(this.#e.memory.buffer, at, got), k)
    }
    this.#e.blood_free(at, PIECE)
    return out
  }

  #wall() { return BigInt(Date.now()) * 1000n }
  #mono() { return BigInt(Math.floor(performance.now())) }

  #alloc(n) {
    const at = this.#e.blood_alloc(n, 16) >>> 0
    if (at === 0) throw new Error('out of memory')
    return at
  }

  #with(b, work) {
    if (b.length === 0) return work(0)
    const at = this.#alloc(b.length)
    new Uint8Array(this.#e.memory.buffer, at, b.length).set(b)
    const got = work(at)
    this.#e.blood_free(at, b.length)
    return got
  }

  #drop(slot, why) {
    const wire = this.#wires.get(slot)
    this.#wires.delete(slot)
    this.#e.bw_hang_up(this.#h, slot)
    wire?.onclose(why)
  }

  #soon() {
    if (this.#due) return
    this.#due = true
    soon(() => { this.#due = false; this.#round() })
  }

  #round() {
    if (!this.on) return
    clearTimeout(this.#timer)
    const next = BigInt.asUintN(64, this.#e.bw_round(this.#h, this.#wall(), this.#mono()))
    if (this.#armed && this.#e.bw_is_cut(this.#h) === 1) return this.#fail()
    const at = this.#alloc(PIECE)
    for (const [slot, wire] of [...this.#wires]) {
      for (;;) {
        const n = this.#e.bw_receive(this.#h, slot, at, PIECE)
        if (n < 0) { this.#drop(slot, 'the server hung up'); break }
        if (n > 0) wire.onbytes(new Uint8Array(this.#e.memory.buffer, at, n).slice())
        if (n < PIECE) break
      }
    }
    this.#e.blood_free(at, PIECE)
    if (next !== MAX) {
      const wait = Number(next - this.#mono())
      if (wait <= 0) this.#soon()
      else this.#timer = setTimeout(() => this.#round(), Math.min(wait, 60_000))
    }
    this.onround()
  }

  #fail() {
    this.#armed = false
    this.on = false
    clearTimeout(this.#timer)
    const wires = [...this.#wires.values()]
    this.#wires.clear()
    this.#e.bw_power_cut(this.#h, crypto.getRandomValues(new BigUint64Array(1))[0])
    for (const w of wires) w.onclose('the power failed')
    this.onpower(false)
  }
}
