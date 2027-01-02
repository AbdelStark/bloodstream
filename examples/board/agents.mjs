#!/usr/bin/env node
// Runs agents of the board against a bloodstream server.
//
//   node examples/board/agents.mjs [-s host:port] [name ...]
//
// A name is lead, reader, checker or auditor. Without names this runs all of them, with two readers. Start it
// in several terminals, and kill one in the middle of a task.
import { readFile } from 'node:fs/promises'
import { setUp } from './board.mjs'
import { AREAS, FILES } from './docs.mjs'
import { connect, serverOf } from './tcp.mjs'
import { team } from './team.mjs'
import { work } from './worker.mjs'

const server = serverOf(process.argv)
const names = process.argv.slice(2)
const crew = names.length ? names : ['lead', 'reader', 'reader', 'checker', 'auditor']
const docs = Object.fromEntries(await Promise.all(FILES.map(async (path) => [path, await readFile(new URL(`../../${path}`, import.meta.url), 'utf8')])))
const skills = team(docs, AREAS)
const unknown = crew.find((role) => !Object.hasOwn(skills, role))
if (unknown) {
  console.error(`there is no agent ${unknown}. Choose from ${Object.keys(skills).join(', ')}`)
  process.exit(1)
}

crew.forEach(async (role, i) => {
  const name = `${role}-${process.pid}${crew.indexOf(role) === crew.lastIndexOf(role) ? '' : `-${i}`}`
  for (;;) {
    try {
      const client = await connect(server)
      await setUp(client, Object.keys(skills), { leaseMs: 15_000 })
      await work(client, role, name, skills[role], {
        pace: Number(process.env.PACE_MS ?? 800),
        show: ({ state, task }) => { if (state !== 'idle') console.log(`${name}: ${state}${task ? ` ${task.subject} ${task.seq}` : ''}`) },
      })
    } catch (e) {
      console.error(`${name}: ${e.message}`)
    }
    await new Promise((resolve) => { setTimeout(resolve, 1000) })
  }
})
