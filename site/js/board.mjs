// The board on the website: the server, the agents and the page share one tab.
import { mount } from './board/app.mjs'
import { Machine } from './machine.mjs'

const root = document.getElementById('board')
try {
  const [module, docs] = await Promise.all([
    WebAssembly.compileStreaming(fetch('bloodstream.wasm')),
    fetch('data/docs.json').then((r) => r.json()),
  ])
  await mount(root, {
    machine: { Machine, module }, docs: docs.files, areas: docs.areas,
    linkTo: (path, anchor) => (Object.hasOwn(docs.pages, path) ? `${docs.pages[path]}${anchor ? `#${anchor}` : ''}` : undefined),
  })
} catch (e) {
  root.textContent = `The board does not run in this browser: ${e.message}`
  throw e
}
