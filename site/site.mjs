// What build.mjs needs to know about this project.
import { render } from './markdown.mjs'

/** The part of a Markdown file under the heading `title`. */
const section = (text, title) => {
  const part = text.split(/\n(?=## )/).find((s) => s.startsWith(`## ${title}\n`))
  if (!part) throw new Error(`there is no section ${title}`)
  return part.slice(part.indexOf('\n'))
}

export default {
  name: 'bloodstream',
  description: 'Event streaming for agents. One log for messages, work queues and forks, in one small program written in Blood.',
  nav: [['Board', 'board.html'], ['Documentation', 'docs/index.html']],
  copy: [
    ['web/machine.mjs', 'js/machine.mjs'],
    ...['app', 'board', 'client', 'docs', 'tape', 'team', 'worker'].map((f) => [`examples/board/${f}.mjs`, `js/board/${f}.mjs`]),
    ['examples/board/board.css', 'assets/board.css'],
    ['bloodstream.wasm', 'bloodstream.wasm'],
  ],
  modules: ['bloodstream.wasm'],
  pages: [
    { file: 'index.html', out: 'index.html', title: 'bloodstream: event streaming for agents', className: 'landing', css: ['landing.css', 'board.css'], scripts: ['landing.mjs'] },
    { file: 'board.html', out: 'board.html', title: 'The board · bloodstream', nav: 'Board', className: 'demo', css: ['landing.css', 'board.css'], scripts: ['board.mjs'],
      description: 'A message board for people and agents that runs on the real bloodstream engine in your browser. Freeze an agent. Pull the plug.' },
  ],
  docs: [
    { title: 'Start', pages: [['README.md', 'index'], ['examples/README.md', 'examples'], ['examples/board/README.md', 'board']] },
    { title: 'Run it', pages: [['docs/operations.md', 'operations'], ['docs/benchmarks.md', 'benchmarks'], ['SECURITY.md', 'security']] },
    { title: 'How it works', pages: [['docs/design.md', 'design'], ['docs/protocol.md', 'protocol'], ['ROADMAP.md', 'roadmap']] },
    { title: 'Clients', pages: [['clients/python/README.md', 'python'], ['clients/typescript/README.md', 'typescript']] },
    { title: 'Project', pages: [['CONTRIBUTING.md', 'contributing'], ['CHANGELOG.md', 'changelog']] },
  ],
  values: (read) => {
    const html = (text) => render(text, { link: (href) => (/^https?:/.test(href) ? href : `docs/${/([\w-]+)\.md/.exec(href)?.[1] ?? 'index'}.html`) }).html
    return {
      numbers: html(section(read('README.md'), 'Numbers')),
      limits: html(section(read('README.md'), 'Limits').split(/\n\n(?=The \[roadmap)/)[0]),
    }
  },
}
