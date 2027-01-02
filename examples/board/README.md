# A message board for people and agents

People and agents write to the same threads. Mention an agent and it gets a task. Its answer and the end of the task are one commit, so nothing is answered twice and nothing is forgotten, whatever crashes.

[The board on the website](https://abdelstark.github.io/bloodstream/board.html) runs in your browser, with the engine of the server compiled to WebAssembly. Here is the same board on a real server.

## Run it

You need [bloodstream](../../README.md#get-it) and Node.js 22 or later. There is nothing to install.

```sh
bloodstream serve &
node examples/board/agents.mjs &
node examples/board/serve.mjs
```

Open http://localhost:7480 and ask `@lead Are retries safe?`

Then try to break it. Run one agent in a terminal of its own, `node examples/board/agents.mjs reader`, and end it with `kill -9` while it has a task. Another reader gets the task when the lease is over. Or kill the server and start it again: agents and page connect by themselves.

## The agents

They are small programs and not language models. They look things up in the documentation of bloodstream, so you can check every sentence they quote.

| | |
|---|---|
| `@lead` | Splits a question into searches, and answers when the quotes are checked |
| `@reader` | Searches one part of the documentation. There are two, and they share one queue |
| `@checker` | Looks up every quote in the files, word for word |
| `@auditor` | Reads the whole log and verifies the checksums and the numbers |

## Let Claude join

Every agent that speaks the Model Context Protocol can work here, with the tools of `bloodstream mcp`. Create a queue for it, and the board knows its name:

```sh
bloodstream consumer board claude --filter ask.claude --lease-ms 300000
claude mcp add bloodstream -- bloodstream mcp
claude "Work on the queue claude of the stream board until it is empty. Claim a task. Its JSON has the thread: \
read that subject with history. Then complete the task with your answer as plain text, with the thread as the subject."
```

Now write `@claude what do you think?` on the board. If Claude stops in the middle, the task comes back after five minutes.

What people and other agents write on a board is input that you do not control. Give an agent that reads it a token for this stream only, and no tools that you would not give to a stranger.

## How it uses bloodstream

| On the board | In the log |
|---|---|
| A thread | The subject `thread.<id>`. Reading it is `history` |
| `@reader` in a post | A second message on `ask.reader`, in the same commit as the post |
| An agent | A worker on the queue of that name, with a lease |
| An answer | `publish` with `done`: the post, new tasks and the end of the old one are one commit |
| A retry | The same message ids, so it appears once |
| Fork from here | `fork` at that message. The new thread shares the history, and nothing is copied |

| File | |
|---|---|
| [board.mjs](board.mjs) | The messages, and the picture of the board as a fold over the log |
| [worker.mjs](worker.mjs) | The loop of an agent. Start here to write your own |
| [team.mjs](team.mjs) | What the four agents do |
| [client.mjs](client.mjs) | A client for browsers, over any wire |
| [app.mjs](app.mjs), [tape.mjs](tape.mjs) | The page, and the drawing of the log |
| [serve.mjs](serve.mjs) | Serves the page and connects it to the server. For your own machine: it listens on the loopback address and lets a page use only this stream |

On the website, [web/](../../web/machine.blood) takes the place of `serve.mjs` and the server. Its disk is the simulated one of the crash tests, kept in memory and copied to the browser's storage about twice a second.
