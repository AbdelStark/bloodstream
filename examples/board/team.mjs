// The agents of the board. They are small programs and not language models: they look things up in the
// documentation of bloodstream, and every sentence they quote can be checked. README.md shows how a
// language model joins them.
import { MESSAGE } from './client.mjs'
import { STREAM } from './board.mjs'

const STOP = new Set(('a an and are as at be been but by can do does did for from has have how i if in into is it its may me more my no not of on or ' +
  'our should so than that the their them then there these they this to use used was we were what when where which while who why will with would you your ' +
  'bloodstream happen happens happened get gets tell about please explain middle').split(' '))
const stem = (w) => w.replace(/(?:ies)$/, 'y').replace(/(?:ing|ed|es|s)$/, '').replace(/(.)\1$/, '$1').replace(/e$/, '')
const words = (s) => (s.toLowerCase().match(/[a-z0-9]{2,}/g) ?? []).filter((w) => !STOP.has(w)).map(stem)

/** Words that people say and the documentation does not. */
const SAME = Object.fromEntries(Object.entries({
  backup: 'copy', up: 'backup', die: 'crash stall worker', dies: 'crash stall worker', kill: 'crash', killed: 'crash', agent: 'worker', job: 'task', branch: 'fork', duplicate: 'repeat id', twice: 'repeat once',
  fast: 'speed flush p50', slow: 'flush disk', electricity: 'power', outage: 'power cut', lose: 'lost', loses: 'lost', replica: 'follower', leader: 'primary',
}).map(([k, v]) => [stem(k), v.split(' ').map(stem)]))

const plain = (s) => s.replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[`*]/g, '').replace(/\s+/g, ' ').trim()
export const anchorOf = (h) => plain(h).toLowerCase().replace(/[^\w\- ]/g, '').replace(/ /g, '-')

/** Cuts Markdown files, `{ path: text }`, into the passages that the readers search. */
export function passages(docs) {
  const out = []
  for (const [path, source] of Object.entries(docs)) {
    let heading = ''
    for (const block of source.replace(/```[\s\S]*?```/g, '').split(/\n\s*\n/)) {
      for (const part of block.split(/\n(?=\s*(?:[-*]|\d+\.) )/)) {
        const title = /^#{1,4} (.+)/.exec(part.trim())
        if (title) { heading = title[1]; continue }
        if (/^\s*[|<[]/.test(part)) continue
        const text = plain(part.replace(/^\s*(?:[-*]|\d+\.) /, ''))
        if (text.length < 40) continue
        out.push({ path, heading: plain(heading), anchor: anchorOf(heading), text, words: words(text), about: words(heading) })
      }
    }
  }
  return out
}

/** The best passages for `question`, with a score. */
export function search(list, question, limit = 1) {
  const asked = new Map()
  for (const w of words(question)) {
    asked.set(w, 1)
    for (const s of SAME[w] ?? []) if (!asked.has(s)) asked.set(s, 0.6)
  }
  const rare = new Map([...asked.keys()].map((w) => {
    const n = list.filter((p) => p.words.includes(w) || p.about.includes(w)).length
    return [w, n ? Math.log(1 + list.length / n) : 0]
  }))
  return list.map((p) => {
    let score = 0
    for (const [w, weight] of asked) {
      const n = p.words.filter((x) => x === w).length
      if (n) score += weight * rare.get(w) * ((n * 2.2) / (n + 1.2 * (0.25 + (0.75 * p.words.length) / 40)))
      if (p.about.includes(w)) score += weight * rare.get(w) * 0.6
    }
    return { ...p, score }
  }).filter((p) => p.score > 3).sort((a, b) => b.score - a.score).slice(0, limit)
}

/** The sentences of a passage that answer best, in their order, and not more than about 280 characters. */
function quoteOf(p, question) {
  if (p.text.length <= 300) return p.text
  const sentences = p.text.match(/[^.!?]+[.!?]+(?:\s|$)|[^.!?]+$/g) ?? [p.text]
  const asked = new Set(words(question).flatMap((w) => [w, ...(SAME[w] ?? [])]))
  const hits = (i) => words(sentences[i]).filter((w) => asked.has(w)).length
  let best = 0
  for (let i = 1; i < sentences.length; i++) if (hits(i) > hits(best)) best = i
  let [from, to] = [best, best + 1]
  const size = () => sentences.slice(from, to).join('').length
  while (to < sentences.length && size() + sentences[to].length <= 280) to++
  while (from > 0 && size() + sentences[from - 1].length <= 280) from--
  return sentences.slice(from, to).join('').trim()
}

const question = (text) => text.replace(/(?<![\w@])@[a-z0-9_-]+/g, '').trim()
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** The skills of the team. `docs` is `{ path: text }` and `areas` is who reads what: `{ name: [path] }`. */
export function team(docs, areas) {
  const list = passages(docs)
  const names = Object.keys(areas)
  // The checker reads the files again and not the list that the readers searched.
  const whole = Object.fromEntries(Object.entries(docs).map(([path, text]) => [path, plain(text.replace(/\n\s*(?:[-*]|\d+\.) /g, '\n'))]))

  return {
    // Splits a question for the readers, and answers it when the checker is done.
    async lead(ask, { thread }) {
      if (!ask.done) {
        const q = question(ask.text)
        if (!q) return [{ body: { text: 'Ask me something about bloodstream.' } }]
        return [{
          body: { kind: 'plan', job: ask.job, text: `I split this into ${names.length} searches: ${names.join(', ')}.` },
          asks: names.map((area, part) => ({ agent: 'reader', area, part, q, job: ask.job })),
        }]
      }
      const posts = (await thread()).filter((p) => p.job === ask.done)
      if (posts.some((p) => p.kind === 'answer')) return []
      const best = posts.filter((p) => p.kind === 'quote').flatMap((p) => p.cites).sort((a, b) => b.score - a.score).slice(0, 2)
      return [{
        id: `answer-${ask.done}`,
        body: { kind: 'answer', job: ask.done, text: best.length ? best[0].quote : 'The documentation does not say. A person has to answer this one.', cites: best },
      }]
    },

    // Searches one part of the documentation, or all of it if somebody asks directly.
    async reader(ask) {
      const q = question(ask.q ?? ask.text)
      const [hit] = search(list.filter((p) => !ask.area || areas[ask.area].includes(p.path)), q)
      const body = { kind: 'quote', job: ask.job, part: ask.part, text: hit ? `Found in ${hit.path}:` : `Nothing about this in ${ask.area ?? 'the documentation'}.` }
      if (hit) body.cites = [{ path: hit.path, anchor: hit.anchor, heading: hit.heading, quote: quoteOf(hit, q), score: Math.round(hit.score * 10) / 10 }]
      return [{ body, asks: ask.area ? [{ agent: 'checker', job: ask.job }] : [] }]
    },

    // Waits for all readers, then looks up every quote, word for word. A direct question is about the whole thread.
    async checker(ask, { thread }) {
      const direct = ask.by !== undefined
      const posts = (await thread()).filter((p) => direct || p.job === ask.job)
      const quotes = posts.filter((p) => p.kind === 'quote')
      if (!direct && (new Set(quotes.map((p) => p.part)).size < names.length || posts.some((p) => p.kind === 'check'))) return []
      const cites = quotes.flatMap((p) => p.cites)
      const wrong = cites.filter((c) => !whole[c.path]?.includes(c.quote)).length
      const text = !cites.length ? 'There is no quote to check.'
        : wrong ? `${wrong} of ${plural(cites.length, 'quote')} cannot be found in the files.`
          : `${plural(cites.length, 'quote')} compared with the files, word for word. ${cites.length === 1 ? 'It is' : 'All are'} correct.`
      if (direct) return [{ body: { kind: 'check', text } }]
      return [{ id: `check-${ask.job}`, body: { kind: 'check', job: ask.job, text }, asks: [{ agent: 'lead', done: ask.job }] }]
    },

    // Reads the whole log of the board and checks it.
    async auditor(ask, { client }) {
      const began = performance.now()
      const info = (await client.info(STREAM)).streams[0]
      let [next, bytes, messages, other, last] = [info.first_seq, 0, 0, 0, info.first_seq - 1]
      const holes = []
      for (;;) {
        const piece = await client.log(STREAM, next)
        for (const r of piece.records) {
          bytes += r.size
          if (r.kind !== MESSAGE) { other++; continue }
          if (r.seq !== last + 1) holes.push(r.seq)
          last = r.seq
          messages++
        }
        if (piece.next === next || piece.next > piece.last) break
        next = piece.next
      }
      const ms = performance.now() - began
      const found = holes.length ? `Numbers are missing before ${holes.join(', ')}.` : 'Every checksum fits, and no number is missing.'
      return [{ body: { kind: 'audit', text: `I read the log from message ${info.first_seq} to ${last}: ${plural(messages, 'message')}, ${plural(other, 'other record')}, ${(bytes / 1024).toFixed(1)} KB, in ${ms.toFixed(1)} ms. ${found}` } }]
    },
  }
}
