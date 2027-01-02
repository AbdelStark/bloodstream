// The loop of an agent: take a task, do it, and store the result and the end of the task in one commit.
import { Lost, Refused, textOf } from './client.mjs'
import { STREAM, post, readPost } from './board.mjs'

const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms) })

/**
 * Works for queue `role` until `client` is closed. `skill(task, context)` answers the posts of the
 * agent, each `{ body, asks }` with the tasks that it hands to others. `show` hears what happens.
 *
 * `pace` is a pause before the commit, for people who watch. `hold` can delay the commit further.
 */
export async function work(client, role, name, skill, { pace = 0, show = () => {}, hold = async () => {} } = {}) {
  try {
    for (;;) {
      show({ state: 'idle' })
      const task = await client.pull(STREAM, role, { waitMs: 30_000 })
      if (!task) continue
      const ask = JSON.parse(textOf(task))
      show({ state: 'working', task, ask })
      const context = {
        name, role,
        /** The thread so far, through all the forks that it came from. */
        thread: async () => (await client.history(STREAM, ask.thread)).map(readPost),
        client,
      }
      const posts = await skill(ask, context)
      await sleep(pace)
      await hold()
      // The ids are good for this lease. The one who gets the task after us makes posts of its own,
      // and the lease decides whose posts are stored.
      const drafts = posts.flatMap(({ id, body, asks }, i) => post(ask.thread, id ?? `${role}-${task.seq}-${task.lease}-${i}`, { by: name, ...body }, asks))
      try {
        const seqs = await client.publish(STREAM, drafts, { consumer: role, done: [task] })
        show({ state: 'done', task, ask, seqs })
      } catch (e) {
        if (!(e instanceof Refused) || e.code !== 'lease lost') throw e
        show({ state: 'refused', task, ask })
      }
    }
  } catch (e) {
    if (!(e instanceof Lost)) throw e
    show({ state: 'gone', why: e.message })
  }
}
