// Draws the end of the log: one mark for each record, in the order of the log. An arc leads from a
// message to the one before it on the same subject. Marks on one bar were stored in one commit.
import { CONTROL, FORK, MESSAGE } from './client.mjs'

const NS = 'http://www.w3.org/2000/svg'
const STEP = 15
const BASE = 92
const HEIGHT = 124

function shape(name, attributes, parent, title) {
  const e = document.createElementNS(NS, name)
  for (const [k, v] of Object.entries(attributes)) e.setAttribute(k, v)
  if (title) e.appendChild(document.createElementNS(NS, 'title')).textContent = title
  parent.appendChild(e)
  return e
}

const kindOf = (r) => r.kind === MESSAGE ? `message ${r.seq} on ${r.subject}`
  : r.kind === FORK ? `fork: ${r.subject} begins at message ${r.seq}`
    : `${{ deliver: 'task handed out', settle: 'task done', create: 'queue created', restore: 'queue carried over', reset: 'start of a segment' }[r.label] ?? r.label} (${r.subject || 'server'})`

/** Draws `log` into the `<svg>`. The subject `marked` stands out. `scale` makes everything larger. */
export function drawTape(svg, log, marked, scale = 1) {
  const width = Math.max(240, svg.parentElement.clientWidth) / scale
  const shown = log.slice(-Math.floor((width - 16) / STEP))
  svg.setAttribute('viewBox', `0 0 ${width} ${HEIGHT}`)
  svg.setAttribute('width', width * scale)
  svg.setAttribute('height', HEIGHT * scale)
  svg.replaceChildren()
  if (!shown.length) return
  const first = shown[0].index
  const x = (index) => 12 + (index - first) * STEP
  shape('path', { d: `M0 ${BASE}H${x(shown.at(-1).index)}`, class: 'line' }, svg)

  let lastCommit = shown.length - 1
  while (lastCommit > 0 && shown[lastCommit - 1].more) lastCommit--

  const arcs = shape('g', { class: 'arcs' }, svg)
  const marks = shape('g', { class: 'marks' }, svg)
  shown.forEach((r, i) => {
    const at = x(r.index)
    const mine = r.subject === marked
    const fresh = i >= lastCommit ? ' fresh' : ''
    if (r.more && i + 1 < shown.length) shape('path', { d: `M${at} ${BASE + 20}h${STEP}`, class: `commit${fresh}` }, marks)
    if (r.kind !== CONTROL && r.back >= 0) {
      const from = Math.max(x(r.back), -60)
      const reach = at - from
      const up = Math.min(reach * 0.5, BASE - 16)
      shape('path', { d: `M${from} ${BASE - 8}C${from} ${BASE - 8 - up * 1.3} ${at} ${BASE - 8 - up * 1.3} ${at} ${BASE - 8}`, class: `arc${mine ? ' mine' : ''}${r.kind === FORK || r.forked ? ' fork' : ''}` }, arcs)
    }
    if (r.kind === CONTROL) shape('circle', { cx: at, cy: BASE, r: 2.5, class: `event${fresh}` }, marks, kindOf(r))
    else shape('rect', { x: at - 4, y: BASE - 8, width: 8, height: 16, class: `${r.subject.startsWith('ask.') ? 'ask' : 'message'}${mine ? ' mine' : ''}${fresh}` }, marks, kindOf(r))
  })
}

/** One line about the newest commit. */
export function lastCommit(log) {
  let at = log.length - 1
  if (at < 0) return 'The log is empty.'
  while (at > 0 && log[at - 1].more) at--
  const commit = log.slice(at)
  const posts = commit.filter((r) => r.kind === MESSAGE && r.subject.startsWith('thread.')).length
  const asks = commit.filter((r) => r.kind === MESSAGE && r.subject.startsWith('ask.')).length
  const done = commit.filter((r) => r.label === 'settle').length
  const parts = [posts && `${posts} post`, asks && `${asks} new task${asks > 1 ? 's' : ''}`, done && `${done} task done`, commit.some((r) => r.kind === FORK) && '1 fork'].filter(Boolean)
  const what = parts.length ? parts.join(' + ') : commit[0].label || 'one record'
  return `Newest commit: ${what}. ${commit.length > 1 ? `${commit.length} records, all or nothing.` : '1 record.'}`
}
